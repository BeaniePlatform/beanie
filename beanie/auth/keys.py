"""
Signing keys for JWTs: ES256 (P-256, the default), Ed25519 (named "Ed25519" as RFC 9864 says,
not the deprecated "EdDSA") and RS256
(RSA, at least 2048 bits). The user gives the keys as PEM text, the library
never makes or stores a private key on its own. A `KeyRing` has one key that
signs and any number that only verify, which is what a key rotation needs.

Needs the extra `beanie[auth-jwt]` (joserfc and cryptography).

Rules followed: RFC 7515 (JWS), RFC 7517 (JWK), RFC 7518 (algorithms),
RFC 8037 (Ed25519 keys), RFC 9864 (the algorithm name Ed25519), RFC 8725 (a fixed list of algorithms, a key as strong as
the algorithm).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from copy import deepcopy
from typing import Any, Final, Protocol, TypeAlias, cast

from beanie._optional import missing

try:
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives.asymmetric.rsa import (
        RSAPrivateKey,
        RSAPublicKey,
    )
    from cryptography.hazmat.primitives.asymmetric.types import PrivateKeyTypes
    from cryptography.hazmat.primitives.serialization import (
        load_pem_private_key,
        load_pem_public_key,
    )
    from joserfc.errors import JoseError
    from joserfc.jwk import ECKey, OKPKey, RSAKey
except ModuleNotFoundError as error:
    raise missing(error, extra="auth-jwt") from error

from beanie.exceptions import JWTSetupError

ES256: Final = "ES256"
ED25519: Final = "Ed25519"  # RFC 9864 names it so, "EdDSA" is deprecated
RS256: Final = "RS256"
ALGORITHMS: Final = (ES256, ED25519, RS256)
MIN_RSA_BITS: Final = 2048
MAX_RSA_BITS: Final = 8192  # RFC 7518 section 8.6: an upper limit too
GENERATED_RSA_BITS: Final = 3072
_KID = re.compile(r"[A-Za-z0-9._-]{1,64}")

AnyKey: TypeAlias = ECKey | OKPKey | RSAKey


class JoseKey(Protocol):
    """A key of the JOSE library inside, as far as Beanie shows it. The key
    of `SigningKey.generate`, `from_pem` and `from_jwk` is one; to make a
    `SigningKey` use those, not the constructor."""

    @property
    def is_private(self) -> bool: ...


def _check_kid(kid: str) -> str:
    if not isinstance(kid, str) or not _KID.fullmatch(kid):
        raise JWTSetupError(
            "the kid is 1 to 64 characters from letters, digits, . _ and -, "
            f"not {kid!r}",
            hint="Use a kid containing only letters, digits, '.', '_' or '-', such as kid='key-1'.",
        )
    return kid


def _check_algorithm(alg: str) -> str:
    if alg not in ALGORITHMS:
        raise JWTSetupError(
            f"the algorithm must be one of {', '.join(ALGORITHMS)}, "
            f"not {alg!r}",
            hint=f"Choose one of {', '.join(ALGORITHMS)}, for example alg='ES256'.",
        )
    return alg


def _check_rsa_minimum(bits: int) -> None:
    if bits < MIN_RSA_BITS:
        raise JWTSetupError(
            f"an RSA key needs at least {MIN_RSA_BITS} bits, "
            f"this one has {bits}",
            hint=f"Generate an RSA key of at least {MIN_RSA_BITS} bits (3072 recommended).",
        )


def _refuse_weak_rsa_pem(raw: bytes) -> None:
    """
    Refuse a PEM RSA key below the minimum before joserfc reads it: joserfc
    warns about such a key, and a warning must not need a filter change.
    """
    for load in (_load_private, load_pem_public_key):
        try:
            loaded = load(raw)
        except (ValueError, TypeError, UnsupportedAlgorithm):
            continue
        if isinstance(loaded, RSAPrivateKey | RSAPublicKey):
            _check_rsa_minimum(loaded.key_size)
        return


def _load_private(raw: bytes) -> PrivateKeyTypes:
    return load_pem_private_key(raw, password=None)


def _alg_of(key: object) -> str:
    """The algorithm that fits a key, after the strength checks."""
    if isinstance(key, ECKey):
        if key.curve_name != "P-256":
            raise JWTSetupError(
                f"an EC key must be on the curve P-256, not {key.curve_name}",
                hint="Generate an EC key on the P-256 (prime256v1) curve for ES256.",
            )
        return ES256
    if isinstance(key, OKPKey):
        if key.curve_name != "Ed25519":
            raise JWTSetupError(
                f"an OKP key must be Ed25519, not {key.curve_name}",
                hint="Generate an Ed25519 key for the Ed25519 algorithm.",
            )
        return ED25519
    if not isinstance(key, RSAKey):
        raise JWTSetupError(
            "the key must be a joserfc key of type ECKey, OKPKey, or RSAKey",
            hint="To load a PEM key, use SigningKey.from_pem(...).",
        )
    bits = key.public_key.key_size
    _check_rsa_minimum(bits)
    if bits > MAX_RSA_BITS:
        raise JWTSetupError(
            f"an RSA key of more than {MAX_RSA_BITS} bits is refused, "
            f"this one has {bits}",
            hint=f"Use an RSA key between {MIN_RSA_BITS} and {MAX_RSA_BITS} bits (3072 recommended).",
        )
    return RS256


def _import(pem: str | bytes) -> AnyKey:
    raw = pem.encode() if isinstance(pem, str) else pem
    _refuse_weak_rsa_pem(raw)
    for kind in (ECKey, OKPKey, RSAKey):
        try:
            return kind.import_key(raw)
        except (JoseError, ValueError, TypeError):
            continue
    raise JWTSetupError(
        "this text is not a PEM key (EC, Ed25519 or RSA)",
        hint="Pass a valid PEM-encoded EC (P-256), Ed25519, or RSA key.",
    )


class SigningKey:
    """
    One key with its `kid`. It can sign when it has the private part, and
    always verifies. `public_jwk()` is what the JWKS document publishes.
    The key type, curve, and RSA size must meet the algorithm requirements.
    """

    def __init__(self, key: JoseKey, *, kid: str, alg: str) -> None:
        self.kid = _check_kid(kid)
        self.alg = _check_algorithm(alg)
        found = _alg_of(key)
        if self.alg != found:
            raise JWTSetupError(
                f"the algorithm {self.alg!r} does not fit this key, "
                f"it is a key for {found}",
                hint=f"Use alg={found!r} with this key.",
            )
        source = cast(AnyKey, key)
        try:
            source.check_use("sig")
            source.check_alg(self.alg)
            source.check_key_op("verify")
            if source.is_private:
                source.check_key_op("sign")

            jwk = deepcopy(source.as_dict(private=source.is_private))
            jwk.update(kid=self.kid, alg=self.alg, use="sig")
            self._key = type(source).import_key(jwk)
        except JoseError as exc:
            raise JWTSetupError(
                "the key metadata conflicts with its JWT signature use",
                hint=(
                    "Use a JWK intended for signatures with a matching "
                    "algorithm. Its key operations must permit verification "
                    "and, for a private key, signing."
                ),
            ) from exc

    @property
    def can_sign(self) -> bool:
        return bool(self._key.is_private)

    @property
    def key(self) -> JoseKey:
        """The key of the JOSE library, with the kid and the algorithm set."""
        return self._key

    def __repr__(self) -> str:
        what = "private" if self.can_sign else "public"
        return f"SigningKey(kid={self.kid!r}, alg={self.alg!r}, {what})"

    # -- making ---------------------------------------------------------------------

    @classmethod
    def generate(cls, alg: str = ES256, *, kid: str) -> SigningKey:
        """
        A new key, for a test or for the command that prints one. Keep the
        key outside the database, in a secret store.
        """
        _check_algorithm(alg)
        _check_kid(kid)
        key: AnyKey
        if alg == ES256:
            key = ECKey.generate_key("P-256")
        elif alg == ED25519:
            key = OKPKey.generate_key("Ed25519")
        else:
            key = RSAKey.generate_key(GENERATED_RSA_BITS)
        return cls(key, kid=kid, alg=alg)

    @classmethod
    def from_pem(
        cls,
        pem: str | bytes,
        *,
        kid: str,
        alg: str | None = None,
        sign: bool = True,
    ) -> SigningKey:
        """
        A key from PEM text, private or public. The algorithm is found from
        the key, or checked against `alg` when given. `sign=False` keeps
        only the public part, for a key that is being retired.
        """
        _check_kid(kid)
        parsed = _import(pem)
        found = _alg_of(parsed)
        if parsed.is_private and not sign:
            parsed = type(parsed).import_key(parsed.as_dict(private=False))
        return cls(parsed, kid=kid, alg=found if alg is None else alg)

    # -- using ----------------------------------------------------------------------

    def public_jwk(self) -> dict[str, Any]:
        """An independent snapshot of the public JWK, including its metadata."""
        return deepcopy(self._key.as_dict(private=False))

    def to_pem(self, *, private: bool = True) -> str:
        """The key as PEM text. The private part only if the key has it."""
        if private and not self.can_sign:
            raise JWTSetupError(
                "this key has no private part",
                hint="Call to_pem(private=False) to export the public key.",
            )
        return bytes(self._key.as_pem(private=private)).decode()


class KeyRing:
    """
    The keys of one issuer. The first key that can sign signs (or the one
    named by `signing`), all of them verify and are published. A token names
    its key by `kid`, an unknown `kid` is refused, never "try every key".
    """

    def __init__(self, *keys: SigningKey, signing: str | None = None) -> None:
        if not keys:
            raise JWTSetupError(
                "a KeyRing needs at least one key",
                hint="Pass at least one SigningKey, for example KeyRing(SigningKey.generate(kid='k1')).",
            )
        seen: set[str] = set()
        for key in keys:
            if key.kid in seen:
                raise JWTSetupError(
                    f"two keys have the same kid {key.kid!r}",
                    hint="Give every SigningKey in the KeyRing a distinct kid.",
                )
            seen.add(key.kid)
        self._keys = tuple(keys)
        self._by_kid = {key.kid: key for key in keys}
        chosen: SigningKey | None
        if signing is not None:
            chosen = self._by_kid.get(signing)
            if chosen is None or not chosen.can_sign:
                raise JWTSetupError(
                    f"the signing key {signing!r} is not in the ring or has "
                    "no private part",
                    hint="Set signing= to the kid of a key in the ring that has a private part.",
                )
        else:
            chosen = next((k for k in keys if k.can_sign), None)
        self._signing = chosen

    @property
    def keys(self) -> tuple[SigningKey, ...]:
        return self._keys

    @property
    def signing_key(self) -> SigningKey | None:
        return self._signing

    def require_signing_key(self) -> SigningKey:
        if self._signing is None:
            raise JWTSetupError(
                "this KeyRing has no signing key: give it a key with a "
                "private part",
                hint="Add a SigningKey with a private key to the KeyRing before signing tokens.",
            )
        return self._signing

    def find(self, kid: str) -> SigningKey | None:
        """The key named `kid`, or `None` when the ring has no such key."""
        return self._by_kid.get(kid)

    def __iter__(self) -> Iterable[SigningKey]:
        return iter(self._keys)

    def jwks(self) -> dict[str, Any]:
        """The JWKS document (RFC 7517 section 5): public parts only."""
        return {"keys": [key.public_jwk() for key in self._keys]}


__all__ = [
    "JoseKey",
    "KeyRing",
    "SigningKey",
]

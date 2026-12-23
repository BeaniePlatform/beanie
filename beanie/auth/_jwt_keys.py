"""
The asymmetric half of `beanie.auth._jwt`: sign with the signing key of a
`KeyRing`, verify with the key the token names by `kid`. Needs the extra
`beanie[auth-jwt]`.

Rules of RFC 8725: the algorithm list is fixed by us and the algorithm of the
header must be the one of the key, `none` and the HMAC algorithms are not in
the list (so the public key cannot be used as an HMAC secret), no key is ever
taken from the token (`jwk`, `jku`, `x5u`, `x5c` refuse the token), `crit` is
refused, an unknown `kid` is refused and never answered by trying every key.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, cast

from beanie._optional import missing

try:
    from joserfc import jws
    from joserfc.errors import JoseError
except ModuleNotFoundError as error:
    raise missing(error, extra="auth-jwt") from error

from beanie.auth._jwt import (
    HINT,
    TYPE,
    check_issued_token_length,
    refuse_header,
)
from beanie.auth.keys import ALGORITHMS, AnyKey, KeyRing
from beanie.exceptions import TokenError


def sign(ring: KeyRing, claims: Mapping[str, Any]) -> str:
    key = ring.require_signing_key()
    header = {"alg": key.alg, "typ": TYPE, "kid": key.kid}
    payload = json.dumps(claims, separators=(",", ":")).encode()
    token = jws.serialize_compact(
        header, payload, cast(AnyKey, key.key), algorithms=[key.alg]
    )
    check_issued_token_length(token)
    return token


def verify(ring: KeyRing, token: str, header: Mapping[str, Any]) -> None:
    """Check the header and the signature, or raise `TokenError`."""
    refuse_header(header, ALGORITHMS, kid_required=True)
    alg = header["alg"]
    kid = header["kid"]
    key = ring.find(kid)
    if key is None:
        raise TokenError("the kid is not a key of this issuer", hint=HINT)
    if key.alg != alg:
        raise TokenError("the algorithm is not the one of the key", hint=HINT)
    try:
        jws.deserialize_compact(token, cast(AnyKey, key.key), algorithms=[alg])
    except (JoseError, ValueError) as error:
        # ValueError: text that cannot be UTF-8, joserfc does not wrap it
        raise TokenError("the signature is wrong", hint=HINT) from error

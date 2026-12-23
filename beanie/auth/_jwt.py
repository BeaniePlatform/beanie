"""
Our own JWT access tokens: signed and verified with joserfc (extra `auth-jwt`).

Follows RFC 9068 (the JWT profile for access tokens: the type `at+jwt` and
the required claims `iss`, `sub`, `aud`, `exp`, `iat`, `jti`, `client_id`) and
RFC 8725 (best practice: one fixed algorithm, never `none`, check `iss`, `aud`
and `exp`, check the type so other tokens cannot pass for this one, a key as
long as the hash, UTF-8).

A JWT cannot be revoked, it ends at its `exp`. Keep the access time short, or
use opaque access tokens, which are checked in the database.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from beanie._b64 import b64url_decode
from beanie._optional import require
from beanie.auth._jose_header import header_refusal, normal_typ
from beanie.auth._json_text import loads_utf8
from beanie.exceptions import JWTSetupError, TokenError, TokenExpiredError

if TYPE_CHECKING:
    from beanie.auth.keys import KeyRing

ALGORITHM = "HS256"
TYPE = "at+jwt"
# the media type form the header policy compares with (RFC 7515 section 4.1.9)
ACCEPTED_TYPES = (normal_typ(TYPE),)
HINT = "Get a new token from the server that issued it."
MIN_KEY = 32
MAX_LEEWAY = timedelta(minutes=5)
MAX_LENGTH = 4096


def looks_like_jwt(text: str) -> bool:
    """Distinguish compact JWT shape from opaque token text."""
    return text.count(".") == 2


@dataclass(frozen=True, slots=True)
class JWTConfig:
    """
    How our JWTs are signed and checked. Give either a `secret` (HS256, one
    shared secret) or `keys` (a `KeyRing` of asymmetric keys, ES256 by
    default, needs the extra `beanie[auth-jwt]`), not both.
    """

    issuer: str
    audience: str
    secret: str | bytes | None = field(default=None, repr=False)
    keys: KeyRing | None = None
    leeway: timedelta = timedelta(seconds=30)

    def __post_init__(self) -> None:
        for field_name, value in (
            ("issuer", self.issuer),
            ("audience", self.audience),
        ):
            if not isinstance(value, str) or not value:
                raise JWTSetupError(
                    f"the JWT {field_name} must be non-empty text",
                    hint="For example, set issuer='https://api.example.com' and audience='api'.",
                )
        if (self.secret is None) == (self.keys is None):
            raise JWTSetupError(
                "give JWTConfig either a secret or keys, one of them",
                hint="Pass either secret=... or keys=KeyRing(...), not both or neither.",
            )
        if not timedelta(0) <= self.leeway <= MAX_LEEWAY:
            raise JWTSetupError(
                "the leeway is 0 to 5 minutes (RFC 7519: a few minutes)",
                hint="Set leeway between timedelta(0) and timedelta(minutes=5).",
            )
        if self.secret is not None:
            # the claims of a token are judged by joserfc (extra auth-jwt)
            require("joserfc")
        if self.secret is not None and len(self.key) < MIN_KEY:
            raise JWTSetupError(
                f"the JWT secret needs at least {MIN_KEY} bytes, as long as "
                "the SHA-256 hash it is used with",
                hint=f"Generate a random secret of at least {MIN_KEY} bytes.",
            )

    @property
    def key(self) -> bytes:
        secret = self.secret
        if secret is None:
            raise JWTSetupError(
                "this JWTConfig has keys, not a secret",
                hint="Use config.keys for asymmetric JWT signing instead of config.key.",
            )
        return secret if isinstance(secret, bytes) else secret.encode()


def _read(text: str) -> bytes:
    return b64url_decode(text, lambda msg: TokenError(msg, hint=HINT))


def _json(value: Mapping[str, Any]) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode()


def check_issued_token_length(token: str) -> None:
    length = len(token)
    if length > MAX_LENGTH:
        raise JWTSetupError(
            f"the JWT has {length} characters, exceeding the maximum "
            f"of {MAX_LENGTH}",
            hint="Give the token fewer scopes or use an opaque access token.",
        )


def encode(config: JWTConfig, claims: Mapping[str, Any]) -> str:
    if config.keys is not None:
        from beanie.auth._jwt_keys import sign

        return sign(config.keys, claims)
    from joserfc import jws
    from joserfc.jwk import OctKey

    header = {"alg": ALGORITHM, "typ": TYPE}
    token = jws.serialize_compact(
        header,
        _json(claims),
        OctKey.import_key(config.key),
        algorithms=[ALGORITHM],
    )
    check_issued_token_length(token)
    return token


def _object(raw: bytes, what: str) -> dict[str, Any]:
    try:
        value = loads_utf8(raw)
    except ValueError as error:
        raise TokenError(
            f"the {what} of the token is not valid", hint=HINT
        ) from error
    if not isinstance(value, dict):
        raise TokenError(
            f"the {what} of the token is not an object", hint=HINT
        )
    return value


def _text(claims: Mapping[str, Any], name: str) -> str:
    value = claims.get(name)
    if not isinstance(value, str) or not value:
        raise TokenError(f"the claim {name!r} must be text", hint=HINT)
    return value


def refuse_header(
    header: Mapping[str, Any],
    algorithms: Collection[str],
    *,
    kid_required: bool = False,
) -> None:
    """The header policy for our own tokens, or `TokenError`."""
    reason = header_refusal(
        header, algorithms, types=ACCEPTED_TYPES, kid_required=kid_required
    )
    if reason is not None:
        raise TokenError(reason, hint=HINT)


def refuse_claims(
    config: JWTConfig, claims: Mapping[str, Any], now: datetime
) -> None:
    """The claims policy for our own tokens, or `TokenError`."""
    # the registry needs joserfc: checked at `JWTConfig`, so imported here
    from joserfc.errors import ExpiredTokenError, JoseError

    from beanie.auth._jose_claims import claims_registry

    registry = claims_registry(
        issuers=[config.issuer],
        audience=config.audience,
        leeway=int(config.leeway.total_seconds()),
        now=lambda: int(now.timestamp()),
        sub={"essential": True},
        iat={"essential": True},
        jti={"essential": True},
        client_id={"essential": True},
    )
    try:
        registry.validate(dict(claims))
    except ExpiredTokenError as error:
        raise TokenExpiredError(
            "the claim 'exp' says the token has expired",
            hint="Ask for a new token (refresh, or sign in again).",
        ) from error
    except JoseError as error:
        claim = getattr(error, "claim", "the token")
        raise TokenError(
            f"the claim {claim!r} is refused: {error.description}", hint=HINT
        ) from error
    _text(claims, "client_id")


def decode(config: JWTConfig, token: str, now: datetime) -> dict[str, Any]:
    """The claims of a valid token, or `TokenError`."""
    if len(token) > MAX_LENGTH:
        raise TokenError("the token is too long", hint=HINT)
    parts = token.split(".")
    if len(parts) != 3:
        raise TokenError("the token must have three parts", hint=HINT)
    header = _object(_read(parts[0]), "header")
    if config.keys is not None:
        from beanie.auth._jwt_keys import verify

        verify(config.keys, token, header)
    else:
        from joserfc import jws
        from joserfc.errors import JoseError
        from joserfc.jwk import OctKey

        # one fixed algorithm: the token does not choose, `none` is no choice
        refuse_header(header, (ALGORITHM,))
        try:
            jws.deserialize_compact(
                token,
                OctKey.import_key(config.key),
                algorithms=[ALGORITHM],
            )
        except (JoseError, ValueError) as error:
            raise TokenError("the signature is wrong", hint=HINT) from error
    claims = _object(_read(parts[1]), "claims")
    refuse_claims(config, claims, now)
    return claims

"""
The JWKS document of our own keys (RFC 7517 section 5), what the adapters
serve at `/.well-known/jwks.json` so that other services can verify our
tokens. Public parts only, cached by clients for a few minutes.
"""

from __future__ import annotations

import json
from typing import Any

from beanie.auth._core import Auth
from beanie.exceptions import JWTSetupError

PATH = "/.well-known/jwks.json"
MAX_AGE = 300  # seconds a client may keep the document
MEDIA_TYPE = "application/jwk-set+json"  # RFC 7517 section 8.5.1


def check_max_age(max_age: int) -> int:
    if (
        isinstance(max_age, bool)
        or not isinstance(max_age, int)
        or max_age < 0
    ):
        raise JWTSetupError(
            f"max_age is a number of seconds, 0 or more, not {max_age!r}",
            hint="Pass a non-negative integer for max_age, for example `max_age=300`.",
        )
    return max_age


def build(auth: Auth[Any], max_age: int) -> tuple[bytes, dict[str, str]]:
    """The body and the headers of the answer. Fails if `Auth` has no keys."""
    check_max_age(max_age)
    config = auth.jwt
    if config is None or config.keys is None:
        raise JWTSetupError(
            "there is no JWKS to publish: the Auth needs asymmetric keys, "
            "Auth(tokens=TokenSettings(jwt=JWTConfig(keys=KeyRing(...), issuer=..., audience=...)))",
            hint="Configure Auth(tokens=TokenSettings(jwt=JWTConfig(keys=KeyRing(...), issuer=..., audience=...))).",
        )
    body = json.dumps(config.keys.jwks(), separators=(",", ":")).encode()
    return body, {"Cache-Control": f"public, max-age={max_age}"}

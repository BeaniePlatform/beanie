"""
The claims policy every reader of a token of another party shares: the
issuer, the audience, the end and the start of the token, judged by the
registry of joserfc (RFC 7519 section 4.1) with one clock and one leeway. A
caller adds its own claims through `more` and keeps its own rules for the rest.
"""

from collections.abc import Callable, Sequence

from beanie._optional import missing

try:
    from joserfc.jwt import ClaimsOption, JWTClaimsRegistry
except ModuleNotFoundError as error:
    raise missing(error, extra="auth-jwt") from error


def claims_registry(
    *,
    issuers: Sequence[str],
    audience: str,
    leeway: int,
    now: Callable[[], int] | None = None,
    **more: ClaimsOption,
) -> JWTClaimsRegistry:
    """
    A registry that needs `iss` (one of `issuers`), `aud` (naming `audience`)
    and `exp`, and checks `exp`, `nbf` and `iat` against `now` (whole seconds,
    the time of joserfc when None) and `leeway` seconds. NaN and Infinity are
    no NumericDate and are refused; a whole number too big for a float is one.
    """
    return JWTClaimsRegistry(
        now=now,
        leeway=leeway,
        iss={"essential": True, "values": list(issuers)},
        aud={"essential": True, "value": audience},
        exp={"essential": True},
        **more,
    )

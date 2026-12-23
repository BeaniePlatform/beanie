"""
The header policy of a compact JWT, for every caller that reads a token of
another party (`ExternalJWTStrategy`, `OIDC`): one place for what no caller
may relax. The caller gives its own algorithms and, if it wants them, the
token types and the `kid` (RFC 8725 sections 3.1, 3.5, 3.10 and 3.11: a
caller names its algorithms, a key never comes from the token, `crit` is not
understood).
"""

from collections.abc import Collection, Mapping
from typing import Any, Final

from beanie._b64 import b64url_decode
from beanie.auth._json_text import json_object
from beanie.exceptions import TokenError

# a key the token brings with it is never used
KEY_HEADERS: Final = ("jwk", "jku", "x5u", "x5c")


def decode_segment(text: str) -> bytes:
    """One part of a token as bytes: strict base64url (RFC 7515 section 2)."""
    return b64url_decode(text, TokenError)


def normal_typ(value: str) -> str:
    """RFC 7515 section 4.1.9: no "/" means `application/` is meant."""
    text = value.lower()
    return text if "/" in text else f"application/{text}"


def parse_header(token: str) -> dict[str, Any] | None:
    """The header of a token of three parts, or None. Nothing trusted yet."""
    parts = token.split(".")
    if len(parts) != 3 or not all(parts):
        return None
    try:
        return json_object(decode_segment(parts[0]))
    except TokenError:
        return None


def header_refusal(
    header: Mapping[str, Any],
    algorithms: Collection[str],
    *,
    types: Collection[str] | None = None,
    kid_required: bool = False,
) -> str | None:
    """
    Why the header is refused, or None. `algorithms` are the names the caller
    accepts. `types` are the token types the caller accepts, already through
    `normal_typ`; None asks nothing about `typ`. `kid_required` asks for a
    non-empty `kid`.
    """
    alg = header.get("alg")
    if not isinstance(alg, str) or alg not in algorithms:
        return "the algorithm is not accepted"
    for name in KEY_HEADERS:
        if name in header:
            return f"the header has {name!r}, a key from a token is never used"
    if "crit" in header:
        return "the token needs an extension we do not know"
    if types is not None:
        typ = header.get("typ")
        if not isinstance(typ, str) or normal_typ(typ) not in types:
            return "the type of the token is not accepted"
    if kid_required:
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            return "the header has no kid, or it is not text"
    return None

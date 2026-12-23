"""
The claims of an OpenID Connect Back-Channel Logout 1.0 token.

The provider POSTs a signed token that says "the sessions of this person end".
This module checks what is specific to that token (section 2.4 and 2.6 of the
specification), after the signature, the issuer, the audience and the times
were checked like for any other token of the provider. Everything fails
closed.

What this module does not do, on purpose: it does not check the `typ` header
(the specification only recommends `logout+jwt`, and Auth0 documents its own
sample with `JWT`; the `events` claim and the missing `nonce` already tell it
from an id_token), and it does not remember `jti` (the store is a separate
step).

Internal and temporary: the names are decided later.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

from beanie.exceptions import LogoutTokenError

EVENT: Final = "http://schemas.openid.net/event/backchannel-logout"
MAX_ID: Final = 255  # Core section 2: a sub is at most 255 ASCII characters


@dataclass(frozen=True, slots=True)
class LogoutRequest:
    """Whose sessions end: the person (`subject`), one session (`sid`), or both."""

    subject: str | None
    sid: str | None
    jti: str
    expires_at: float


def _text(claims: dict[str, Any], name: str) -> str | None:
    value = claims.get(name)
    if value is None:
        return None
    if (
        not isinstance(value, str)
        or not value
        or len(value.encode("utf-8")) > MAX_ID
    ):
        raise LogoutTokenError(
            f"the {name} claim is not valid",
            hint=f"Configure the provider to send a non-empty string {name} claim of at most {MAX_ID} bytes.",
        )
    return value


def read_claims(claims: dict[str, Any]) -> LogoutRequest:
    """The request in a logout token whose signature and times were checked."""
    if "nonce" in claims:
        raise LogoutTokenError(
            "a logout token has no nonce",
            hint="Configure the provider to omit the nonce claim from back-channel logout tokens.",
        )
    events = claims.get("events")
    if not isinstance(events, dict) or not isinstance(events.get(EVENT), dict):
        raise LogoutTokenError(
            "the events claim has no backchannel-logout member",
            hint="Configure the provider to include the backchannel-logout events claim.",
        )
    jti = claims.get("jti")
    if not isinstance(jti, str) or not jti:
        raise LogoutTokenError(
            "the jti claim is missing",
            hint="Configure the provider to include a unique jti claim in logout tokens.",
        )
    subject = _text(claims, "sub")
    sid = _text(claims, "sid")
    if subject is None and sid is None:
        raise LogoutTokenError(
            "the token has neither sub or sid",
            hint="Configure the provider to include sub or sid in back-channel logout tokens.",
        )
    expires = claims.get("exp")
    if isinstance(expires, bool) or not isinstance(expires, (int, float)):
        raise LogoutTokenError(
            "the exp claim is missing",
            hint="Configure the provider to include a numeric exp claim in logout tokens.",
        )
    return LogoutRequest(subject, sid, jti, float(expires))

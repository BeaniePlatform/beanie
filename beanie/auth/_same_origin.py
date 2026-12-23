"""
Where does a request come from.

A gateway (Cloudflare Access, IAP, Pomerium) signs the browser in with its own
cookie and adds a signed header to every request it lets through, also to a
request that another site made the browser send. The CSRF check of Beanie sees
only cookies the app sees, so for a credential that is not a cookie and is
added on its own (a gateway header, HTTP Basic) the adapter can ask that a
request that changes something, or opens a WebSocket, comes from the page of
the app. A key in a header (`X-API-Key`) is not asked: a browser never adds it
by itself, and a page of another site cannot send it without a CORS check.

The rule, in order:

1. An `Origin` that is the address of the app or one of `allowed_origins`
   passes, whatever `Sec-Fetch-Site` says (a listed site is trusted as the
   app itself, like `CrossOriginProtection` of Go 1.25). The match is exact:
   scheme, host and port, no pattern, no wildcard, no subdomain.
2. Else a browser says where a request comes from in `Sec-Fetch-Site`
   (`same-origin` and `none` pass, anything else does not).
3. With no such header an `Origin` that is not listed does not pass.
4. With neither header the request does not come from a browser (curl, a
   service) and passes.

Why this is safe: the browser sets `Origin` and `Sec-Fetch-Site` itself and a
page cannot forge them, and a client that is not a browser has no credential
that is added on its own.

On by default in `FastAPIAuth` and `StarletteBackend` (`same_origin=True` of
`BrowserSettings`); `BrowserSettings(same_origin=False)` turns
it off (and logs a warning).
Every origin in `allowed_origins` is trusted completely: a script on that site
can make requests in the name of the person. List only sites that you control.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from urllib.parse import urlsplit

from beanie._checks import check_list
from beanie.exceptions import AuthSetupError

log = logging.getLogger("beanie.auth")

_DEFAULT_PORTS = {"http": 80, "https": 443}
_HINT = (
    "Write each origin as scheme://host or scheme://host:port, for example "
    "https://app.example.com or http://[::1]:3000. A pattern, a wildcard, "
    "a path and a subdomain rule are not accepted: list every site that "
    "you trust."
)


def _key(text: str) -> tuple[str, str, int] | None:
    """The scheme, the host and the port of an origin, or None when the text
    is not exactly an origin (a path, query, fragment, wildcard or pattern)."""
    if (
        not text
        or not text.isprintable()
        or any(c in text for c in "*?#^$()|{}\\ ")
    ):
        return None
    if "[" in text or "]" in text:
        # The brackets enclose a whole IPv6 host, with only a port after them.
        authority = text.partition("://")[2]
        if re.fullmatch(r"\[[0-9A-Fa-f:.]+\](?::[0-9]+)?", authority) is None:
            return None
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if scheme not in _DEFAULT_PORTS or not host:
        return None
    if parts.path or parts.username is not None:
        return None
    if port == 0 or parts.netloc.endswith(":"):
        return None
    return scheme, host, port or _DEFAULT_PORTS[scheme]


def origin_host(text: str) -> str | None:
    """The host of an origin (lower case, no port), or None when the text is
    not exactly an origin: the one reading of an `Origin` header."""
    key = _key(text)
    return None if key is None else key[1]


def check_allowed_origins(allowed: Iterable[str]) -> tuple[str, ...]:
    """The list of `allowed_origins` as a tuple, or an `AuthSetupError` that
    names the entry that is not exactly an origin."""
    check_list(
        "allowed_origins",
        allowed,
        AuthSetupError,
        example="origin",
    )
    listed = tuple(allowed)
    for text in listed:
        if not isinstance(text, str) or _key(text) is None:
            raise AuthSetupError(
                f"allowed_origins: {text!r} is not an origin. {_HINT}",
                hint=_HINT,
            )
    return listed


def warn_check_is_off(adapter: str) -> None:
    """The one warning of an adapter that is made with `BrowserSettings(same_origin=False)`."""
    log.warning(
        "%s: the same-origin check is off: a page of another site can make "
        "the browser send a request that changes data with a gateway header "
        "or HTTP Basic. Turn it off only if your gateway makes this check.",
        adapter,
    )


def _matches_origin(
    origin: str,
    *,
    scheme: str,
    host: str,
    allowed: Iterable[str],
) -> bool:
    asked = _key(origin)
    return asked is not None and (
        asked == _key(f"{scheme}://{host}")
        or any(asked == _key(item) for item in allowed)
    )


def accepted_origin(
    origins: Sequence[str],
    *,
    scheme: str,
    host: str,
    allowed: Iterable[str],
) -> bool:
    """Require one valid app or configured Origin, without fetch metadata."""
    if len(origins) != 1:
        return False
    return _matches_origin(
        origins[0], scheme=scheme, host=host, allowed=allowed
    )


def same_origin(
    headers: Mapping[str, str],
    *,
    scheme: str,
    host: str,
    allowed: Iterable[str] = (),
) -> bool:
    """Whether a request with these (lower case) headers comes from the page
    of the app, which is `scheme://host`, or from an allowed origin."""
    origin = headers.get("origin")
    if origin is not None and _matches_origin(
        origin, scheme=scheme, host=host, allowed=allowed
    ):
        return True
    site = headers.get("sec-fetch-site")
    if site is not None:
        return site in ("same-origin", "none")
    return origin is None

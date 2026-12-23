"""
The names of the auth code that another program sees: the default names of the
cookies that a browser holds, and the scheme that starts a stored password
hash. The value of a member is the promise; the name of a member is internal.
The registry is in `tests/ci/wire_surface.json`.
"""

from enum import StrEnum

from beanie._wire import wire


@wire("auth", literals=True)
class CookieName(StrEnum):
    """The default names of the cookies (each can be changed in the adapter)."""

    SESSION = "beanie_session"
    CSRF = "beanie_csrf"
    OAUTH = "beanie_oauth"


@wire("auth", literals=True)
class HashScheme(StrEnum):
    """The text that starts a password hash made by Beanie: it is stored in
    the database and tells which scheme made the hash."""

    SCRYPT = "beanie_scrypt"

"""
The four answers a failed login can have. The code is what the client sees,
the reason is for the server log only: it must never reach the client, so
that nobody can find out which e-mails have accounts. The constants live
with `OAuthError` in `beanie.exceptions._auth`.
"""

from beanie.exceptions._auth import (
    ACCESS_DENIED,
    CANCELLED,
    CODES,
    OAUTH_STATUS,
    PROVIDER_ERROR,
    SESSION_EXPIRED,
)

__all__ = [
    "ACCESS_DENIED",
    "CANCELLED",
    "CODES",
    "OAUTH_STATUS",
    "PROVIDER_ERROR",
    "SESSION_EXPIRED",
]

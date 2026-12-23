"""
CSRF protection for the cookie login. The token is made from the secret of
the session, so it belongs to that session and nobody can guess it without
the session. The browser script reads it from a cookie that it can see and
sends it back in a header on every request that changes something.
"""

from __future__ import annotations

import hashlib
import hmac

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


def csrf_token(session_secret: str) -> str:
    return hmac.new(
        session_secret.encode(), b"beanie-csrf-v1", hashlib.sha256
    ).hexdigest()


def _tokens_equal(sent: str, expected: str) -> bool:
    """Whether the token that was sent is the expected one, in constant time.
    Compared as bytes: `compare_digest` refuses text that is not ASCII."""
    return hmac.compare_digest(
        sent.encode("utf-8", "replace"), expected.encode("utf-8", "replace")
    )


def _csrf_ok(session_secret: str, sent: str | None) -> bool:
    if not sent:
        return False
    return _tokens_equal(sent, csrf_token(session_secret))


__all__ = [
    "csrf_token",
]

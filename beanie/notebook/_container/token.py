"""The one check of the `Authorization: Bearer <token>` header of the
runner and of its gateway."""

import hmac


def bearer_matches(header: str, secret: bytes) -> bool:
    """Whether `header` is `Bearer ` and the secret, compared in constant
    time. An empty secret or a header without the prefix is not a match."""
    if not secret or not header.startswith("Bearer "):
        return False
    return hmac.compare_digest(header.removeprefix("Bearer ").encode(), secret)

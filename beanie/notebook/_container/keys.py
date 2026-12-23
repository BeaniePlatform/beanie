"""
Keys made from a token for one purpose each.

The token of the panel is a password; using it as it is for something else
(the key that hides the person in the labels of a container, the name of a
panel) would hand that password to a place it does not belong. A key made with
HMAC from a fixed label per purpose cannot be turned back into the token and
is different for each purpose.
"""

from __future__ import annotations

import hashlib
import hmac


def derive(token: str, purpose: str) -> str:
    """A key for `purpose`, made from `token` (and not the token)."""
    return hmac.new(
        token.encode("utf-8"),
        f"beanie-notebook:{purpose}:v1".encode(),
        hashlib.sha256,
    ).hexdigest()

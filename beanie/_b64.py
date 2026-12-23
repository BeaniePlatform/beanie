"""
base64url without padding, written and read in one way (RFC 7515 section 2).

The reader is strict: no padding, no whitespace, no other characters and no
length that cannot be (4k+1). Python would quietly drop such characters and so
read a different text than the one that was signed. The error is the class the
caller asks for, never a raw `binascii.Error`.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Callable

_SEGMENT = re.compile(r"[A-Za-z0-9_-]*")


def b64url_encode(raw: bytes) -> str:
    """The bytes as base64url text without padding."""
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def b64url_decode(
    text: str, error: Callable[[str], Exception] = ValueError
) -> bytes:
    """The bytes of a strict base64url text; a text that is not one raises
    `error(message)`."""
    if not _SEGMENT.fullmatch(text) or len(text) % 4 == 1:
        raise error("the text is not base64url")
    decoded = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    if b64url_encode(decoded) != text:
        raise error("the text is not base64url")
    return decoded

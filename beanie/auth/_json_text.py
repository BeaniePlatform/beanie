"""JSON read from UTF-8 bytes, with one refusal for every unreadable text."""

import json
from typing import Any

from beanie._json import loads_bounded


def loads_utf8(raw: bytes) -> Any:
    """
    The JSON value of UTF-8 bytes. A bad UTF-8 sequence, a bad JSON text and
    a text nested deeper than the parser reads all raise `ValueError`
    (`json.JSONDecodeError` for the last two).
    """
    text = raw.decode("utf-8")
    try:
        return loads_bounded(text)
    except RecursionError as error:
        raise json.JSONDecodeError(
            "the JSON text is nested too deeply", text, 0
        ) from error


def json_object(raw: bytes) -> dict[str, Any] | None:
    """A JSON object from UTF-8 bytes only (RFC 8725 section 3.7), or None."""
    try:
        value = loads_utf8(raw)
    except ValueError:  # a bad UTF-8 sequence, a bad text, too deep
        return None
    return value if isinstance(value, dict) else None

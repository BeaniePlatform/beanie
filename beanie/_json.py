"""JSON parsing with an explicit nesting-depth limit across Python versions."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

DEFAULT_MAX_JSON_DEPTH = 256
_JSON_STRUCTURAL_TOKEN = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|([\[\]{}])')


def exceeds_json_depth(
    text: str, max_depth: int = DEFAULT_MAX_JSON_DEPTH
) -> bool:
    """Return True when `text` opens more than `max_depth` nested JSON containers."""
    if text.count("[") + text.count("{") <= max_depth:
        return False
    depth = 0
    for match in _JSON_STRUCTURAL_TOKEN.finditer(text):
        token = match.group(1)
        if token is None:
            continue
        if token in "[{":
            depth += 1
            if depth > max_depth:
                return True
        else:
            depth = max(0, depth - 1)
    return False


def loads_bounded(
    text: str,
    *,
    max_depth: int = DEFAULT_MAX_JSON_DEPTH,
    parse_constant: Callable[[str], Any] | None = None,
) -> Any:
    """Parse JSON text, raising `RecursionError` when nesting exceeds `max_depth`."""
    if exceeds_json_depth(text, max_depth):
        raise RecursionError("JSON nesting is too deep to parse")
    return json.loads(text, parse_constant=parse_constant)

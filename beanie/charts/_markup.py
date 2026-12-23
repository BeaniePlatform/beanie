"""The only place where text and numbers become markup.

Everything that comes from the data (a series name, a label, a value) goes
through `text()`, `attr()` or `number()` here; no other module builds markup
from data by hand. The text is escaped, cut at a limit, and stripped of
control characters and of the characters XML forbids.
"""

from __future__ import annotations

import hashlib
import html
import json
import math
from collections.abc import Mapping

from beanie._text import shorten
from beanie.charts._tokens import MAX_LABEL
from beanie.exceptions import ChartError

_REMOVED = {c: None for c in range(32) if c not in (9, 10, 13)}
_REMOVED.update({0x2028: None, 0x2029: None, 0x7F: None})
# characters XML 1.0 forbids: U+FFFE, U+FFFF and the lone surrogates
_REMOVED.update({0xFFFE: None, 0xFFFF: None})
_REMOVED.update({code: None for code in range(0xD800, 0xE000)})
# the `d` of a path is made of our own numbers and may be long
_PATH_LIMIT = 400_000
_SPEC_ESCAPES = {
    "<": "\\u003c",
    ">": "\\u003e",
    "&": "\\u0026",
    "\u2028": "\\u2028",
    "\u2029": "\\u2029",
}


def plain(value: object) -> str:
    """The text of a value without control characters and not cut: the
    identity of a group, a category, a panel or a cell. Cut it with `clean`
    or `text` only where it is drawn."""
    return str(value).translate(_REMOVED)


def clean(value: object, limit: int = MAX_LABEL) -> str:
    """The text of a value, without control characters, cut at `limit`."""
    return shorten(str(value).translate(_REMOVED), limit)


def text(value: object, limit: int = MAX_LABEL) -> str:
    """Text for a markup body or an attribute value, escaped."""
    return html.escape(clean(value, limit), quote=True)


def number(value: float) -> str:
    """A finite number with at most two decimals and no trailing zeros."""
    if not math.isfinite(value):
        raise ChartError(
            f"the number {value!r} is not finite",
            hint="Remove the inf and nan values from the data first.",
        )
    result = f"{value:.2f}".rstrip("0").rstrip(".")
    return "0" if result in ("", "-0") else result


def attrs(values: Mapping[str, object]) -> str:
    """
    A string of attributes. A float is written with `number()`, a bool as a
    boolean attribute written with an empty value (`hidden=""`, valid in HTML
    and in XML), None and False are left out, anything else goes through
    `text()`.
    """
    parts = []
    for name, value in values.items():
        if value is None or value is False:
            continue
        key = name.rstrip("_").replace("_", "-")
        if value is True:
            parts.append(f'{key}=""')
        elif isinstance(value, float):
            parts.append(f'{key}="{number(value)}"')
        elif isinstance(value, int):
            parts.append(f'{key}="{value}"')
        else:
            limit = _PATH_LIMIT if key == "d" else 400
            parts.append(f'{key}="{text(value, limit)}"')
    return " ".join(parts)


def element(
    name: str, values: Mapping[str, object], body: str | None = None
) -> str:
    """An element. `body` is markup that is already safe; None gives `<x/>`."""
    prefix = f"{name} {attrs(values)}".rstrip()
    if body is None:
        return f"<{prefix}/>"
    return f"<{prefix}>{body}</{name}>"


def spec_json(spec: object) -> str:
    """
    The JSON of the inert spec block. `<`, `>`, `&` and the two line
    separators are written as escapes, so a label cannot end the block.
    """
    raw = json.dumps(
        spec, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    return "".join(_SPEC_ESCAPES.get(char, char) for char in raw)


def short_hash(value: str) -> str:
    """Eight hex characters of a hash, for stable ids."""
    return hashlib.sha1(
        value.encode("utf-8"), usedforsecurity=False
    ).hexdigest()[:8]

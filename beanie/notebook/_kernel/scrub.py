"""
Keeping the login out of what a cell shows.

The cell of a direct notebook holds a database client, so it can read its own
login. What this does is keep the login out of what is SHOWN and STORED: the
kernel wipes it from the output before it cuts the output (a cut that lands in
the middle of the password would leave its start), and the runner wipes it
again from everything that arrives (the string of the operator, which the
kernel never sees). It is best effort, and the docs say what it does not cover
(a cell that re-encodes the secret on purpose: base64, hex, reversed, upper
case, spaced out).

What is wiped: the whole connection strings, the password (as it is, and
percent-encoded in several ways), when it is long enough not to be an ordinary
word. The user name alone is not wiped, it is an ordinary word.

A text that arrives in pieces is wiped across the pieces; a connection string
that is cut in two pieces can show the user name and the start of the host,
the password never.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import quote, quote_plus, unquote_plus

MASK = "[login hidden]"
MIN_ALONE = 4  # a password shorter than this is wiped only inside a string
MAX_DEPTH = 50  # deeper parts of a value are replaced, never walked
DEEP = "[too deep]"
_ESCAPE = re.compile(r"%[0-9A-Fa-f]{2}")


class Scrubber:
    def __init__(
        self,
        secrets: Iterable[str],
        *,
        password: str | None = None,
    ) -> None:
        patterns: set[str] = set()
        for secret in secrets:
            patterns.update(_forms(secret))
        if password and len(password) >= MIN_ALONE:
            patterns.update(_forms(password))
        # the longest first: a whole string is wiped before its parts
        self._patterns = sorted(
            (p for p in patterns if p), key=len, reverse=True
        )
        # each pattern as a regular expression in which the two hex digits of
        # a percent escape match in any case; the letters of the secret itself
        # stay case sensitive. The copies that differ only in the case of an
        # escape are one expression.
        seen: dict[str, str] = {}
        for pattern in self._patterns:
            seen.setdefault(_lower_percent(pattern), pattern)
        self._expressions = [_expression(p) for p in seen.values()]
        if self._expressions:
            joined = "|".join(expr.pattern for expr in self._expressions)
            self._combined: re.Pattern[str] | None = re.compile(joined)
            self._combined_bytes: re.Pattern[bytes] | None = re.compile(
                joined.encode("utf-8")
            )
        else:
            self._combined = None
            self._combined_bytes = None

    def __repr__(self) -> str:
        return f"Scrubber({len(self._patterns)} patterns)"

    @property
    def longest(self) -> int:
        """The length of the longest thing it wipes (how much of the end of a
        text a later piece can still complete)."""
        return len(self._patterns[0]) if self._patterns else 0

    def partial_tail(self, text: str) -> int:
        """How many characters at the end of `text` could be the start of
        something that is wiped (a later piece may complete it). Percent
        escapes and letters are compared without case: it may hold a little
        too much, never too little."""
        lowered = text.lower()
        best = 0
        for pattern in self._patterns:
            start = pattern.lower()
            for size in range(min(len(start) - 1, len(lowered)), best, -1):
                if lowered.endswith(start[:size]):
                    best = size
                    break
        return best

    def text(self, text: str) -> str:
        if self._combined is None:
            return text
        return self._combined.sub(MASK, text)

    def value(self, value: Any, _depth: int = 0) -> Any:
        """The value with every string in it wiped (lists, tuples, sets and
        dicts, keys too, and bytes are walked; numbers, booleans and None are
        left as they are). Deeper than `MAX_DEPTH` is replaced, not walked."""
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, bytes):
            if self._combined_bytes is None:
                return value
            return self._combined_bytes.sub(MASK.encode("utf-8"), value)
        if not isinstance(value, list | tuple | set | frozenset | dict):
            return value
        if _depth >= MAX_DEPTH:
            return DEEP
        deeper = _depth + 1
        if isinstance(value, dict):
            return {
                self.value(key, deeper): self.value(item, deeper)
                for key, item in value.items()
            }
        if isinstance(value, frozenset):
            return frozenset(self.value(item, deeper) for item in value)
        if isinstance(value, set):
            return {self.value(item, deeper) for item in value}
        if isinstance(value, tuple):
            return tuple(self.value(item, deeper) for item in value)
        return [self.value(item, deeper) for item in value]


def _forms(secret: str) -> set[str]:
    base = {secret, quote(secret, safe=""), quote(secret), quote_plus(secret)}
    # the same percent forms in lower case (%2f, %40): a driver or a cell
    # may print them either way
    base.update(_lower_percent(form) for form in list(base))
    forms = set(base)
    for form in base:
        forms.add(repr(form)[1:-1])
        forms.add(json.dumps(form, ensure_ascii=True)[1:-1])
        forms.add(json.dumps(form, ensure_ascii=False)[1:-1])
    return forms


def _expression(pattern: str) -> re.Pattern[str]:
    """The pattern as a regular expression: the digits of a percent escape
    match in either case, everything else exactly."""
    parts = []
    last = 0
    for found in _ESCAPE.finditer(pattern):
        parts.append(re.escape(pattern[last : found.start()]))
        digits = "".join(
            f"[{c.lower()}{c.upper()}]" if c.isalpha() else c
            for c in found.group(0)[1:]
        )
        parts.append("%" + digits)
        last = found.end()
    parts.append(re.escape(pattern[last:]))
    return re.compile("".join(parts))


def _lower_percent(text: str) -> str:
    return _ESCAPE.sub(lambda found: found.group(0).lower(), text)


def for_uri(uri: str, extra: Iterable[str] = ()) -> Scrubber:
    """A scrubber for one connection string: the whole string, its password
    (both decoded as PyMongo reads it and as written in the URI), and any
    additional secret values such as an encryption root key."""
    netloc = uri.split("://", 1)[-1].split("/", 1)[0].split("?", 1)[0]
    userinfo, at, _ = netloc.rpartition("@")
    _user, colon, raw_password = (
        userinfo.partition(":") if at else ("", "", "")
    )
    decoded = unquote_plus(raw_password) if colon else None
    secrets = [uri]
    if decoded and len(decoded) >= MIN_ALONE and raw_password != decoded:
        secrets.append(raw_password)
    for item in extra:
        if item and len(item) >= MIN_ALONE:
            secrets.append(item)
    return Scrubber(
        secrets,
        password=decoded,
    )

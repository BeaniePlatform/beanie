"""The name that is close to a wrong one, for `did_you_mean` and for the text
`did you mean 'x'?`. One helper for the query package and for the MCP package;
the public name is in a module of the private package."""

from __future__ import annotations

import difflib
from collections.abc import Iterable

__all__ = ["close_match", "close_text"]


def close_match(
    word: str, choices: Iterable[str], cutoff: float = 0.6
) -> str | None:
    """The choice that is close to `word` (as close as `cutoff`, 0 to 1), or
    `None`."""
    close = difflib.get_close_matches(
        str(word), sorted(choices), n=1, cutoff=cutoff
    )
    return close[0] if close else None


def close_text(close: str | None) -> str:
    """`; did you mean 'x'?` for a close name, else nothing."""
    return f"; did you mean '{close}'?" if close else ""

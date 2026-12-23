from __future__ import annotations

from collections.abc import Iterable

from beanie._odm.utils.close_match import close_match, close_text

__all__ = ["suggestion"]


def suggestion(word: str, choices: Iterable[str]) -> str:
    """`; did you mean 'x'?` when a choice is close to `word`, else nothing."""
    return close_text(close_match(word, choices))
